"""Three ways the observability could not answer the question it existed for.

Each is a different shape of the same failure — a measurement whose range, resolution or
reachability was decided somewhere other than where the thing it measures is declared.

    AF-291   the label was built from a hand-kept list of four resource words, so every
             parameter behind any other word kept its value: one Prometheus series per
             knowledge entry ever opened
    AF-292   the last finite bucket was 10 s while the facade promises 120 s, so a request
             cut by the deadline and one that took eleven seconds were indistinguishable
    AF-293   the knob that sets that deadline existed only in code, so operations could not
             find it, let alone raise it without rebuilding an image
"""

from __future__ import annotations

import pathlib
from collections.abc import Sequence

import pytest
import yaml
from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S
from ai_council_shared.metrics import (
    grpc_request_duration_seconds,
    http_request_duration_seconds,
)
from prometheus_client import Histogram

ROOT = pathlib.Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "infrastructure" / "docker-compose.yml"
KNOB = "AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S"


def _finite_buckets(histogram: Histogram) -> list[float]:
    """The bucket edges a histogram actually registered, `+Inf` excluded.

    Read off the metric object rather than off the source that declared it: the question is
    what Prometheus will bucket by, and a constant re-read from the module would agree with
    itself even if the Histogram were built from something else.
    """
    # `Sequence`, not `tuple[float, ...]`: the first version said tuple and pyright refused,
    # because `prometheus_client` 0.24 stores a LIST. The annotation was doing exactly what the
    # docstring above rejects — restating someone else's fact — only about the TYPE of a
    # private field rather than about its value, so it would break on a library version rather
    # than on a defect. Pointed out by session 0d. (`_upper_bounds` is private and owes no
    # stability at all, which is why annotating it precisely is worse than not annotating it.)
    bounds: Sequence[float] = histogram._upper_bounds  # noqa: SLF001
    return [b for b in bounds if b != float("inf")]


class TestAHistogramReachesTheCapItMeasures:
    """AF-292. The declared cap is read from the code that declares it, never restated here."""

    @pytest.mark.parametrize(
        ("name", "histogram"),
        [
            ("http_request_duration_seconds", http_request_duration_seconds),
            ("grpc_request_duration_seconds", grpc_request_duration_seconds),
        ],
    )
    def test_the_last_finite_bucket_is_at_or_above_the_declared_deadline(
        self, name: str, histogram: Histogram,
    ) -> None:
        cap = DEFAULT_GRPC_TIMEOUT_S
        assert cap is not None, "the deadline is unset, so this gate has nothing to compare to"
        top = max(_finite_buckets(histogram))

        assert top >= cap, (
            f"{name} tops out at {top}s while the system promises to cut at {cap}s. Everything "
            f"between lands in `+Inf` together, so 'the deadline is hurting somebody' is "
            f"neither observable nor refutable — it can only be heard from a user."
        )

    @pytest.mark.parametrize(
        ("name", "histogram"),
        [
            ("http_request_duration_seconds", http_request_duration_seconds),
            ("grpc_request_duration_seconds", grpc_request_duration_seconds),
        ],
    )
    def test_the_short_end_survived_the_widening(
        self, name: str, histogram: Histogram,
    ) -> None:
        """Control: adding tall buckets must not cost the resolution that was already there."""
        buckets = _finite_buckets(histogram)
        assert min(buckets) <= 0.01, (
            f"{name} lost its sub-10ms resolution; most requests live there and a histogram "
            f"that cannot separate them is as blind at the bottom as it was at the top"
        )


class TestTheKnobIsDeclaredWhereItIsUsed:
    """AF-293. The population is DERIVED — a service is a gRPC client if it names a host."""

    @staticmethod
    def _services() -> dict[str, dict]:
        return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]

    @staticmethod
    def _env_keys(cfg: dict) -> list[str]:
        env = cfg.get("environment") or {}
        return [e.split("=")[0] for e in env] if isinstance(env, list) else list(env)

    def test_every_service_that_calls_another_declares_the_timeout(self) -> None:
        clients = {
            name: self._env_keys(cfg)
            for name, cfg in self._services().items()
            if any(k.endswith("_SERVICE_HOST") for k in self._env_keys(cfg))
        }
        assert clients, (
            "no service names a *_SERVICE_HOST, which means this discovery is broken rather "
            "than the compose file being clean"
        )
        missing = sorted(n for n, keys in clients.items() if KNOB not in keys)

        assert not missing, (
            f"{missing} make gRPC calls and do not declare {KNOB}. It has a default in code, "
            f"so nothing breaks — but a knob that exists only in code cannot be found by the "
            f"operator who needs to raise it on a slow install."
        )

    def test_a_service_with_no_grpc_hosts_is_not_required_to_declare_it(self) -> None:
        """Control: the rule must not be 'every service', or it would prove nothing."""
        non_clients = [
            name for name, cfg in self._services().items()
            if not any(k.endswith("_SERVICE_HOST") for k in self._env_keys(cfg))
        ]
        assert non_clients, "every service is a gRPC client, so the discovery cannot discriminate"
